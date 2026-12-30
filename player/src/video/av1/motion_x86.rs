//! The whole prediction from one reference in one sweep, for x86-64 with AVX2: both
//! filters, the rounding and the write, without an intermediate buffer for the block. It
//! gives the same numbers as the plain code in `inter`, which is the model for it.
//!
//! The block is done in strips of 16, 8 or 4 columns. The horizontal step leaves
//! rows i and i + 1 interleaved, the way pmaddwd wants them, in `pairs`; the
//! vertical one loads them from there in the same instruction that multiplies. That way
//! no moves between registers are needed, and each row is interleaved only once.
//!
//! The bounds are checked once for the whole block, in `block`. After that everything
//! uses pointers: a check for each load cost more than the filter itself.
use super::super::super::plane::{Pixel, PlaneMut, PlaneRef};
use super::super::{MAX_SIZE, Rounding};
use std::arch::x86_64::*;
use std::marker::PhantomData;

/// What becomes of the prediction.
const PIXELS: u8 = 0;
const WORDS: u8 = 1;
const MEAN: u8 = 2;

/// Where the block goes. `KIND` is PIXELS (clipped and written to the picture), WORDS
/// (preds[] minus `bias` to the working memory) or MEAN (the average with the
/// first prediction, which is in `first`, written to the picture).
pub(super) struct Out<'a, P: Pixel, const KIND: u8> {
    pixels: *mut P,
    stride: usize,
    words: *mut i16,
    first: *const i16,
    w: usize,
    h: usize,
    max: i32,
    bias: i32,
    life: PhantomData<&'a mut [P]>,
}

impl<'a, P: Pixel> Out<'a, P, PIXELS> {
    /// To the block with the corner (x, y) in `dst`.
    pub(super) fn pixels(dst: &'a mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize, max: i32) -> Self {
        let pixels = corner(dst, x, y, w, h);
        let null = std::ptr::null_mut();
        Self { pixels, stride: dst.stride(), words: null, first: null, w, h, max, bias: 0, life: PhantomData }
    }
}

impl<'a, P: Pixel> Out<'a, P, WORDS> {
    pub(super) fn words(pred: &'a mut [i16], w: usize, h: usize, bias: i32) -> Self {
        let words = pred[..w * h].as_mut_ptr();
        Self { pixels: std::ptr::null_mut(), stride: 0, words, first: std::ptr::null(), w, h, max: 0, bias, life: PhantomData }
    }
}

impl<'a, P: Pixel> Out<'a, P, MEAN> {
    #[allow(clippy::too_many_arguments)]
    pub(super) fn mean(first: &'a [i16], bias: i32, dst: &'a mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize, max: i32) -> Self {
        let first = first[..w * h].as_ptr();
        let pixels = corner(dst, x, y, w, h);
        Self { pixels, stride: dst.stride(), words: std::ptr::null_mut(), first, w, h, max, bias, life: PhantomData }
    }
}

/// Pointer to the corner of the block, when the whole block lies in the plane.
fn corner<P: Pixel>(dst: &mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize) -> *mut P {
    assert!(w > 0 && h > 0 && x + w <= dst.width() && y + h <= dst.height());
    dst.row_mut(x, y, w).as_mut_ptr()
}

/// The kernels read this many pixels in each row, counted from the first one the filter
/// needs. They read whole registers, so it can be more than the
/// filter needs; `n` is the pairs of taps horizontally.
pub(super) fn reads(bytes: usize, w: usize, n: usize) -> usize {
    match (bytes, n) {
        (_, 0) => w.max(4),
        (1, _) => w.max(8) + 8,
        _ if w <= 4 => 8,
        _ => w + 2 * n - 1,
    }
}

/// What the write needs, ready in registers.
#[derive(Clone, Copy)]
struct Put<P> {
    pixels: *mut P,
    stride: usize,
    words: *mut i16,
    first: *const i16,
    w: usize,
    h: usize,
    max: __m256i,
    /// MEAN: what is added to the sum of the two predictions, and the shift.
    add: __m256i,
    count: __m128i,
}

impl<P: Pixel> Put<P> {
    #[target_feature(enable = "avx2")]
    #[inline]
    fn new<const KIND: u8>(out: &Out<'_, P, KIND>, post: u32) -> Self {
        Put {
            pixels: out.pixels,
            stride: out.stride,
            words: out.words,
            first: out.first,
            w: out.w,
            h: out.h,
            max: _mm256_set1_epi16(out.max as i16),
            // 2 * bias and half the step. The sum saturates: everything outside 16 bits
            // is outside the pixels and is clipped anyway.
            add: _mm256_set1_epi16((2 * out.bias + (1 << post)) as i16),
            count: _mm_cvtsi32_si128(post as i32 + 1),
        }
    }

    /// Sixteen numbers to row `r` from column `c`.
    ///
    /// # Safety
    /// The row and the columns must lie in the block that `Out` was created for.
    #[target_feature(enable = "avx2")]
    #[inline]
    unsafe fn put16<const KIND: u8>(&self, r: usize, c: usize, value: __m256i) {
        debug_assert!(r < self.h && c + 16 <= self.w);
        // SAFETY: the caller's promise; `Out` has checked that the block fits.
        unsafe {
            if KIND == WORDS {
                return _mm256_storeu_si256(self.words.add(r * self.w + c).cast(), value);
            }
            let mut value = value;
            if KIND == MEAN {
                let first = _mm256_loadu_si256(self.first.add(r * self.w + c).cast());
                value = _mm256_sra_epi16(_mm256_adds_epi16(_mm256_adds_epi16(value, first), self.add), self.count);
            }
            let to = self.pixels.add(r * self.stride + c);
            if P::BYTES == 1 {
                _mm_storeu_si128(to.cast(), _mm_packus_epi16(_mm256_castsi256_si128(value), _mm256_extracti128_si256::<1>(value)));
            } else {
                _mm256_storeu_si256(to.cast(), _mm256_min_epi16(_mm256_max_epi16(value, _mm256_setzero_si256()), self.max));
            }
        }
    }

    /// Like `put16` for `N` numbers: eight, four or two.
    ///
    /// # Safety
    /// Like `put16`.
    #[target_feature(enable = "avx2")]
    #[inline]
    unsafe fn put<const KIND: u8, const N: usize>(&self, r: usize, c: usize, value: __m128i) {
        debug_assert!(r < self.h && c + N <= self.w);
        // SAFETY: the caller's promise; `Out` has checked that the block fits.
        unsafe {
            if KIND == WORDS {
                return store::<N>(self.words.add(r * self.w + c).cast(), value);
            }
            let mut value = value;
            if KIND == MEAN {
                let first = self.first.add(r * self.w + c);
                let first = match N {
                    8 => _mm_loadu_si128(first.cast()),
                    4 => _mm_loadl_epi64(first.cast()),
                    _ => _mm_cvtsi32_si128(first.cast::<i32>().read_unaligned()),
                };
                let add = _mm256_castsi256_si128(self.add);
                value = _mm_sra_epi16(_mm_adds_epi16(_mm_adds_epi16(value, first), add), self.count);
            }
            let to = self.pixels.add(r * self.stride + c);
            if P::BYTES == 1 {
                let value = _mm_packus_epi16(value, value);
                match N {
                    8 => _mm_storel_epi64(to.cast(), value),
                    4 => to.cast::<i32>().write_unaligned(_mm_cvtsi128_si32(value)),
                    _ => to.cast::<i16>().write_unaligned(_mm_cvtsi128_si32(value) as i16),
                }
            } else {
                store::<N>(to.cast(), _mm_min_epi16(_mm_max_epi16(value, _mm_setzero_si128()), _mm256_castsi256_si128(self.max)));
            }
        }
    }
}

/// The first `N` 16-bit numbers.
///
/// # Safety
/// It must be possible to write `N` numbers from `to`.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn store<const N: usize>(to: *mut i16, value: __m128i) {
    // SAFETY: the caller's promise.
    unsafe {
        match N {
            8 => _mm_storeu_si128(to.cast(), value),
            4 => _mm_storel_epi64(to.cast(), value),
            _ => to.cast::<i32>().write_unaligned(_mm_cvtsi128_si32(value)),
        }
    }
}

/// Pairs of bytes for pmaddubsw: output `j` in each half takes byte `j + 2 * k`
/// and the next one for pair `k`, counted from the first byte of the half.
static BYTES: [[u8; 32]; 4] = {
    let mut masks = [[0u8; 32]; 4];
    let mut k = 0;
    while k < 4 {
        let mut i = 0;
        while i < 32 {
            masks[k][i] = (2 * k + i % 16 / 2 + i % 2) as u8;
            i += 1;
        }
        k += 1;
    }
    masks
};

/// The same for two rows of eight bytes each in a register of 16, four outputs
/// for each row.
static BYTES4: [[u8; 16]; 2] = {
    let mut masks = [[0u8; 16]; 2];
    let mut k = 0;
    while k < 2 {
        let mut i = 0;
        while i < 16 {
            masks[k][i] = (i / 8 * 8 + 2 * k + i % 8 / 2 + i % 2) as u8;
            i += 1;
        }
        k += 1;
    }
    masks
};

/// The pairs for pmaddwd: four outputs from eight 16-bit numbers.
static WORDS4: [[u8; 16]; 2] = {
    let mut masks = [[0u8; 16]; 2];
    let mut k = 0;
    while k < 2 {
        let mut i = 0;
        while i < 16 {
            // Output i / 4 takes numbers i / 4 + 2 * k and the next one.
            masks[k][i] = (2 * (i / 4 + 2 * k + i % 4 / 2) + i % 2) as u8;
            i += 1;
        }
        k += 1;
    }
    masks
};

#[target_feature(enable = "avx2")]
#[inline]
fn mask32(mask: &[u8; 32]) -> __m256i {
    // SAFETY: the array is 32 bytes.
    unsafe { _mm256_loadu_si256(mask.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn mask16(mask: &[u8; 16]) -> __m128i {
    // SAFETY: the array is 16 bytes.
    unsafe { _mm_loadu_si128(mask.as_ptr().cast()) }
}

/// The middle `2 * N` taps two by two: halved in 16 bits for
/// pmaddubsw (all taps are even, so nothing is lost), in full in 32 bits
/// for pmaddwd.
#[target_feature(enable = "avx2")]
#[inline]
fn byte_taps<const N: usize>(taps: &[i16; 8]) -> [__m256i; N] {
    std::array::from_fn(|k| {
        let (a, b) = (taps[4 - N + 2 * k] >> 1, taps[5 - N + 2 * k] >> 1);
        _mm256_set1_epi16(i16::from_le_bytes([a as u8, b as u8]))
    })
}

#[target_feature(enable = "avx2")]
#[inline]
fn word_taps<const N: usize>(taps: &[i16; 8]) -> [__m256i; N] {
    std::array::from_fn(|k| {
        let (a, b) = (taps[4 - N + 2 * k], taps[5 - N + 2 * k]);
        _mm256_set1_epi32((i32::from(b) << 16) | (i32::from(a) & 0xffff))
    })
}

/// Two 128-bit halves from memory, the first one lowest.
///
/// # Safety
/// It must be possible to read 16 bytes from `low` and from `high`.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn load2(low: *const u8, high: *const u8) -> __m256i {
    // SAFETY: the caller's promise.
    unsafe { _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(_mm_loadu_si128(low.cast())), _mm_loadu_si128(high.cast())) }
}

/// The source: the corner of what is read and the distance between the rows, in bytes.
#[derive(Clone, Copy)]
struct From {
    at: *const u8,
    stride: usize,
    /// Only for debug_assert: what `block` has checked, in bytes and rows.
    row: usize,
    rows: usize,
}

impl From {
    /// Pointer to byte `c` in row `r`, where `len` bytes are to be read.
    ///
    /// # Safety
    /// What is read must lie in the block that `block` has checked.
    #[inline(always)]
    unsafe fn at(&self, r: usize, c: usize, len: usize) -> *const u8 {
        debug_assert!(r < self.rows && c + len <= self.row);
        // SAFETY: the caller's promise.
        unsafe { self.at.add(r * self.stride + c) }
    }
}

/// The rounding in the horizontal step.
#[derive(Clone, Copy)]
struct Round {
    add: __m256i,
    count: __m128i,
}

impl Round {
    /// ( x + add ) >> shift, in lanes of 16 or 32 bits.
    #[target_feature(enable = "avx2")]
    #[inline]
    fn new<const BITS: u32>(add: i32, shift: u32) -> Self {
        let add = if BITS == 16 { _mm256_set1_epi16(add as i16) } else { _mm256_set1_epi32(add) };
        Round { add, count: _mm_cvtsi32_si128(shift as i32) }
    }
}

/// Horizontally over bytes: eight outputs in each half of `bytes`.
#[target_feature(enable = "avx2")]
#[inline]
fn across_bytes<const N: usize>(bytes: __m256i, taps: &[__m256i; N], round: Round) -> __m256i {
    let mut sum = _mm256_maddubs_epi16(_mm256_shuffle_epi8(bytes, mask32(&BYTES[0])), taps[0]);
    for k in 1..N {
        sum = _mm256_add_epi16(sum, _mm256_maddubs_epi16(_mm256_shuffle_epi8(bytes, mask32(&BYTES[k])), taps[k]));
    }
    _mm256_sra_epi16(_mm256_add_epi16(sum, round.add), round.count)
}

/// The same for two rows of four outputs, with eight bytes from each row.
#[target_feature(enable = "avx2")]
#[inline]
fn across_bytes4(bytes: __m128i, taps: &[__m256i; 2], round: Round) -> __m128i {
    let a = _mm_maddubs_epi16(_mm_shuffle_epi8(bytes, mask16(&BYTES4[0])), _mm256_castsi256_si128(taps[0]));
    let b = _mm_maddubs_epi16(_mm_shuffle_epi8(bytes, mask16(&BYTES4[1])), _mm256_castsi256_si128(taps[1]));
    _mm_sra_epi16(_mm_add_epi16(_mm_add_epi16(a, b), _mm256_castsi256_si128(round.add)), round.count)
}

/// Horizontally over sixteen 16-bit pixels: the even outputs and the odd ones, in
/// 32-bit lanes.
///
/// # Safety
/// `from` must be readable for `16 + 2 * N - 1` pixels.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn across16<const N: usize>(from: *const u8, taps: &[__m256i; N], round: Round) -> (__m256i, __m256i) {
    let (mut even, mut odd) = (round.add, round.add);
    for (k, tap) in taps.iter().enumerate() {
        // SAFETY: the last load ends 2 * N - 1 pixels after the sixteen.
        let (a, b) = unsafe { (_mm256_loadu_si256(from.add(4 * k).cast()), _mm256_loadu_si256(from.add(4 * k + 2).cast())) };
        even = _mm256_add_epi32(even, _mm256_madd_epi16(a, *tap));
        odd = _mm256_add_epi32(odd, _mm256_madd_epi16(b, *tap));
    }
    (_mm256_sra_epi32(even, round.count), _mm256_sra_epi32(odd, round.count))
}

/// The same for eight pixels: the even outputs in the lower half, the odd ones in the
/// upper.
///
/// # Safety
/// `from` must be readable for `8 + 2 * N - 1` pixels.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn across8<const N: usize>(from: *const u8, taps: &[__m256i; N], round: Round) -> __m256i {
    let mut sum = round.add;
    for (k, tap) in taps.iter().enumerate() {
        // SAFETY: the last load ends 2 * N - 1 pixels after the eight.
        let both = unsafe { load2(from.add(4 * k), from.add(4 * k + 2)) };
        sum = _mm256_add_epi32(sum, _mm256_madd_epi16(both, *tap));
    }
    _mm256_sra_epi32(sum, round.count)
}

/// Four outputs in 32-bit lanes, from eight 16-bit pixels.
#[target_feature(enable = "avx2")]
#[inline]
fn across4(points: __m128i, taps: &[__m256i; 2], round: Round) -> __m128i {
    let a = _mm_madd_epi16(_mm_shuffle_epi8(points, mask16(&WORDS4[0])), _mm256_castsi256_si128(taps[0]));
    let b = _mm_madd_epi16(_mm_shuffle_epi8(points, mask16(&WORDS4[1])), _mm256_castsi256_si128(taps[1]));
    _mm_sra_epi32(_mm_add_epi32(_mm_add_epi32(a, b), _mm256_castsi256_si128(round.add)), round.count)
}

/// Even and odd outputs in 32-bit lanes, as 16-bit numbers in order.
#[target_feature(enable = "avx2")]
#[inline]
fn weave16(even: __m256i, odd: __m256i) -> __m256i {
    _mm256_blend_epi16::<0xAA>(even, _mm256_slli_epi32::<16>(odd))
}

#[target_feature(enable = "avx2")]
#[inline]
fn weave8(both: __m256i) -> __m128i {
    _mm_blend_epi16::<0xAA>(_mm256_castsi256_si128(both), _mm_slli_epi32::<16>(_mm256_extracti128_si256::<1>(both)))
}

/// The order in `pairs` and thereby in the 32-bit lanes of the vertical step.
/// ORDERED: columns 0 to 3 and 8 to 11 in one register (0 to 3 and 4
/// to 7 when there is only one). ODDS: even columns by themselves.
const ORDERED: bool = false;
const ODDS: bool = true;

/// The vertical step for sixteen columns: `h` rows from `pairs`, two
/// registers per row.
///
/// # Safety
/// `pairs` must have `2 * ( h + 2 * N - 2 )` registers, and the columns from `c`
/// must lie in the block.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down16<P: Pixel, const KIND: u8, const N: usize, const ORDER: bool>(
    pairs: *const __m256i,
    taps: &[__m256i; N],
    round: Round,
    put: &Put<P>,
    c: usize,
) {
    for r in 0..put.h {
        let (mut a, mut b) = (round.add, round.add);
        for (k, tap) in taps.iter().enumerate() {
            // SAFETY: r + 2 * k is at most h + 2 * N - 3.
            let (low, high) = unsafe { (_mm256_loadu_si256(pairs.add(2 * r + 4 * k)), _mm256_loadu_si256(pairs.add(2 * r + 4 * k + 1))) };
            a = _mm256_add_epi32(a, _mm256_madd_epi16(low, *tap));
            b = _mm256_add_epi32(b, _mm256_madd_epi16(high, *tap));
        }
        let (a, b) = (_mm256_sra_epi32(a, round.count), _mm256_sra_epi32(b, round.count));
        let value = if ORDER == ODDS { weave16(a, b) } else { _mm256_packs_epi32(a, b) };
        // SAFETY: the caller's promise.
        unsafe { put.put16::<KIND>(r, c, value) };
    }
}

/// The same for eight columns, one register per row.
///
/// # Safety
/// `pairs` must have `h + 2 * N - 2` registers, and the columns must lie in the block.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down8<P: Pixel, const KIND: u8, const N: usize, const ORDER: bool>(
    pairs: *const __m256i,
    taps: &[__m256i; N],
    round: Round,
    put: &Put<P>,
    c: usize,
) {
    for r in 0..put.h {
        let mut sum = round.add;
        for (k, tap) in taps.iter().enumerate() {
            // SAFETY: r + 2 * k is at most h + 2 * N - 3.
            let both = unsafe { _mm256_loadu_si256(pairs.add(r + 2 * k)) };
            sum = _mm256_add_epi32(sum, _mm256_madd_epi16(both, *tap));
        }
        let sum = _mm256_sra_epi32(sum, round.count);
        let value = if ORDER == ODDS { weave8(sum) } else { _mm_packs_epi32(_mm256_castsi256_si128(sum), _mm256_extracti128_si256::<1>(sum)) };
        // SAFETY: the caller's promise.
        unsafe { put.put::<KIND, 8>(r, c, value) };
    }
}

/// The same for `W` columns, four or two, in half registers.
///
/// # Safety
/// `pairs` must have `h + 2 * N - 2` half registers, and the block must be `W` wide.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down4<P: Pixel, const KIND: u8, const N: usize, const W: usize>(pairs: *const __m128i, taps: &[__m256i; N], round: Round, put: &Put<P>) {
    for r in 0..put.h {
        let mut sum = _mm256_castsi256_si128(round.add);
        for (k, tap) in taps.iter().enumerate() {
            // SAFETY: r + 2 * k is at most h + 2 * N - 3.
            let both = unsafe { _mm_loadu_si128(pairs.add(r + 2 * k)) };
            sum = _mm_add_epi32(sum, _mm_madd_epi16(both, _mm256_castsi256_si128(*tap)));
        }
        let sum = _mm_sra_epi32(sum, round.count);
        // SAFETY: the caller's promise.
        unsafe { put.put::<KIND, W>(r, 0, _mm_packs_epi32(sum, sum)) };
    }
}

/// Both filters.
///
/// # Safety
/// `from` must hold `h + 2 * V - 1` rows of `reads` pixels, and `pairs`
/// must have been checked by `block`.
#[target_feature(enable = "avx2")]
unsafe fn both_ways<P: Pixel, const KIND: u8, const H: usize, const V: usize>(
    from: From,
    filters: (&[i16; 8], &[i16; 8]),
    across: Round,
    down: Round,
    pairs: *mut __m256i,
    put: &Put<P>,
) {
    let (w, rows) = (put.w, put.h + 2 * V - 1);
    let taps_v = word_taps::<V>(filters.1);
    // SAFETY (the whole function): the reads stay within `reads` pixels
    // in `rows` rows, and `pairs` is written with one pair fewer than the rows.
    unsafe {
        if P::BYTES == 1 {
            let taps = byte_taps::<H>(filters.0);
            let mut c = 0;
            while c + 16 <= w {
                let line = |r: usize| across_bytes(load2(from.at(r, c, 24), from.at(r, c + 8, 16)), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(2 * r - 2), _mm256_unpacklo_epi16(prev, next));
                    _mm256_storeu_si256(pairs.add(2 * r - 1), _mm256_unpackhi_epi16(prev, next));
                    prev = next;
                }
                down16::<P, KIND, V, ORDERED>(pairs, &taps_v, down, put, c);
                c += 16;
            }
            if w == 8 {
                // Two rows at a time, one in each half. Four numbers from the row
                // are moved to each half, so that the pairs end up in order.
                let line = |r: usize| across_bytes(load2(from.at(r, 0, 16), from.at(r + 1, 0, 16)), &taps, across);
                let first = _mm256_castsi128_si256(_mm_loadu_si128(from.at(0, 0, 16).cast()));
                let mut prev = _mm256_permute4x64_epi64::<0x10>(across_bytes(first, &taps, across));
                for r in (1..rows).step_by(2) {
                    let two = line(r);
                    let (a, b) = (_mm256_permute4x64_epi64::<0x10>(two), _mm256_permute4x64_epi64::<0x32>(two));
                    _mm256_storeu_si256(pairs.add(r - 1), _mm256_unpacklo_epi16(prev, a));
                    _mm256_storeu_si256(pairs.add(r), _mm256_unpacklo_epi16(a, b));
                    prev = b;
                }
                down8::<P, KIND, V, ORDERED>(pairs, &taps_v, down, put, 0);
            } else if w <= 4 {
                let taps = byte_taps::<2>(filters.0);
                let pairs = pairs.cast::<__m128i>();
                let half = |r: usize| _mm_loadl_epi64(from.at(r, 0, 8).cast());
                let mut prev = across_bytes4(half(0), &taps, across);
                for r in (1..rows).step_by(2) {
                    let two = across_bytes4(_mm_unpacklo_epi64(half(r), half(r + 1)), &taps, across);
                    let next = _mm_unpackhi_epi64(two, two);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_unpacklo_epi16(prev, two));
                    _mm_storeu_si128(pairs.add(r), _mm_unpacklo_epi16(two, next));
                    prev = next;
                }
                down4_or_2::<P, KIND, V>(pairs, &taps_v, down, put);
            }
        } else {
            let taps = word_taps::<H>(filters.0);
            let mut c = 0;
            while c + 16 <= w {
                let line = |r: usize| across16(from.at(r, 2 * c, 32 + 4 * H - 2), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(2 * r - 2), weave16(prev.0, next.0));
                    _mm256_storeu_si256(pairs.add(2 * r - 1), weave16(prev.1, next.1));
                    prev = next;
                }
                down16::<P, KIND, V, ODDS>(pairs, &taps_v, down, put, c);
                c += 16;
            }
            if w == 8 {
                let line = |r: usize| across8(from.at(r, 0, 16 + 4 * H - 2), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(r - 1), weave16(prev, next));
                    prev = next;
                }
                down8::<P, KIND, V, ODDS>(pairs, &taps_v, down, put, 0);
            } else if w <= 4 {
                let taps = word_taps::<2>(filters.0);
                let pairs = pairs.cast::<__m128i>();
                let line = |r: usize| across4(_mm_loadu_si128(from.at(r, 0, 16).cast()), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_blend_epi16::<0xAA>(prev, _mm_slli_epi32::<16>(next)));
                    prev = next;
                }
                down4_or_2::<P, KIND, V>(pairs, &taps_v, down, put);
            }
        }
    }
}

/// # Safety
/// Like `down4`.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down4_or_2<P: Pixel, const KIND: u8, const N: usize>(pairs: *const __m128i, taps: &[__m256i; N], round: Round, put: &Put<P>) {
    // SAFETY: the caller's promise.
    unsafe {
        if put.w == 4 { down4::<P, KIND, N, 4>(pairs, taps, round, put) } else { down4::<P, KIND, N, 2>(pairs, taps, round, put) }
    }
}

/// Horizontal only. The rounding in `round` is that of the two steps in one.
///
/// # Safety
/// `from` must hold `h` rows of `reads` pixels.
#[target_feature(enable = "avx2")]
unsafe fn only_across<P: Pixel, const KIND: u8, const H: usize>(from: From, filter: &[i16; 8], round: Round, bias: __m256i, put: &Put<P>) {
    let w = put.w;
    let half_bias = _mm256_castsi256_si128(bias);
    // SAFETY (the whole function): the reads stay within `reads` pixels
    // in `h` rows and the writes within the block.
    unsafe {
        if P::BYTES == 1 {
            let taps = byte_taps::<H>(filter);
            if w >= 16 {
                for r in 0..put.h {
                    for c in (0..w).step_by(16) {
                        let value = across_bytes(load2(from.at(r, c, 24), from.at(r, c + 8, 16)), &taps, round);
                        put.put16::<KIND>(r, c, if KIND == PIXELS { value } else { _mm256_sub_epi16(value, bias) });
                    }
                }
            } else if w == 8 {
                for r in (0..put.h).step_by(2) {
                    let two = across_bytes(load2(from.at(r, 0, 16), from.at(r + 1, 0, 16)), &taps, round);
                    let two = if KIND == PIXELS { two } else { _mm256_sub_epi16(two, bias) };
                    put.put::<KIND, 8>(r, 0, _mm256_castsi256_si128(two));
                    put.put::<KIND, 8>(r + 1, 0, _mm256_extracti128_si256::<1>(two));
                }
            } else {
                let taps = byte_taps::<2>(filter);
                let half = |r: usize| _mm_loadl_epi64(from.at(r, 0, 8).cast());
                for r in (0..put.h).step_by(2) {
                    let two = across_bytes4(_mm_unpacklo_epi64(half(r), half(r + 1)), &taps, round);
                    let two = if KIND == PIXELS { two } else { _mm_sub_epi16(two, half_bias) };
                    put_4_or_2::<P, KIND>(put, r, two);
                    put_4_or_2::<P, KIND>(put, r + 1, _mm_unpackhi_epi64(two, two));
                }
            }
        } else {
            let taps = word_taps::<H>(filter);
            for r in 0..put.h {
                if w >= 16 {
                    for c in (0..w).step_by(16) {
                        let (even, odd) = across16(from.at(r, 2 * c, 32 + 4 * H - 2), &taps, round);
                        put.put16::<KIND>(r, c, weave16(even, odd));
                    }
                } else if w == 8 {
                    put.put::<KIND, 8>(r, 0, weave8(across8(from.at(r, 0, 16 + 4 * H - 2), &taps, round)));
                } else {
                    let taps = word_taps::<2>(filter);
                    let value = across4(_mm_loadu_si128(from.at(r, 0, 16).cast()), &taps, round);
                    put_4_or_2::<P, KIND>(put, r, _mm_packs_epi32(value, value));
                }
            }
        }
    }
}

/// # Safety
/// The row must lie in the block, which must be four or two wide.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn put_4_or_2<P: Pixel, const KIND: u8>(put: &Put<P>, r: usize, value: __m128i) {
    // SAFETY: the caller's promise.
    unsafe { if put.w == 4 { put.put::<KIND, 4>(r, 0, value) } else { put.put::<KIND, 2>(r, 0, value) } }
}

/// Vertical only, straight from the plane.
///
/// # Safety
/// Like `both_ways`.
#[target_feature(enable = "avx2")]
unsafe fn only_down<P: Pixel, const KIND: u8, const V: usize>(from: From, filter: &[i16; 8], round: Round, bias: __m256i, pairs: *mut __m256i, put: &Put<P>) {
    let (w, rows) = (put.w, put.h + 2 * V - 1);
    // SAFETY (the whole function): as in `both_ways`.
    unsafe {
        if P::BYTES == 1 {
            let taps = byte_taps::<V>(filter);
            let mut c = 0;
            while c + 16 <= w {
                // Eight bytes in each half, so that the pairs end up in order.
                let line = |r: usize| _mm256_permute4x64_epi64::<0x10>(_mm256_castsi128_si256(_mm_loadu_si128(from.at(r, c, 16).cast())));
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(r - 1), _mm256_unpacklo_epi8(prev, next));
                    prev = next;
                }
                for r in 0..put.h {
                    let mut sum = round.add;
                    for (k, tap) in taps.iter().enumerate() {
                        sum = _mm256_add_epi16(sum, _mm256_maddubs_epi16(_mm256_loadu_si256(pairs.add(r + 2 * k)), *tap));
                    }
                    let value = _mm256_sra_epi16(sum, round.count);
                    put.put16::<KIND>(r, c, if KIND == PIXELS { value } else { _mm256_sub_epi16(value, bias) });
                }
                c += 16;
            }
            if c < w {
                let pairs = pairs.cast::<__m128i>();
                let line = |r: usize| {
                    if w == 8 { _mm_loadl_epi64(from.at(r, 0, 8).cast()) } else { _mm_cvtsi32_si128(from.at(r, 0, 4).cast::<i32>().read_unaligned()) }
                };
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_unpacklo_epi8(prev, next));
                    prev = next;
                }
                for r in 0..put.h {
                    let mut sum = _mm256_castsi256_si128(round.add);
                    for (k, tap) in taps.iter().enumerate() {
                        sum = _mm_add_epi16(sum, _mm_maddubs_epi16(_mm_loadu_si128(pairs.add(r + 2 * k)), _mm256_castsi256_si128(*tap)));
                    }
                    let mut value = _mm_sra_epi16(sum, round.count);
                    if KIND != PIXELS {
                        value = _mm_sub_epi16(value, _mm256_castsi256_si128(bias));
                    }
                    if w == 8 { put.put::<KIND, 8>(r, 0, value) } else { put_4_or_2::<P, KIND>(put, r, value) }
                }
            }
        } else {
            let taps = word_taps::<V>(filter);
            let mut c = 0;
            while c + 16 <= w {
                let line = |r: usize| _mm256_loadu_si256(from.at(r, 2 * c, 32).cast());
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(2 * r - 2), _mm256_unpacklo_epi16(prev, next));
                    _mm256_storeu_si256(pairs.add(2 * r - 1), _mm256_unpackhi_epi16(prev, next));
                    prev = next;
                }
                down16::<P, KIND, V, ORDERED>(pairs, &taps, round, put, c);
                c += 16;
            }
            if w == 8 {
                let line = |r: usize| _mm256_permute4x64_epi64::<0x10>(_mm256_castsi128_si256(_mm_loadu_si128(from.at(r, 0, 16).cast())));
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(r - 1), _mm256_unpacklo_epi16(prev, next));
                    prev = next;
                }
                down8::<P, KIND, V, ORDERED>(pairs, &taps, round, put, 0);
            } else if w <= 4 {
                let pairs = pairs.cast::<__m128i>();
                let line = |r: usize| _mm_loadl_epi64(from.at(r, 0, 8).cast());
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_unpacklo_epi16(prev, next));
                    prev = next;
                }
                down4_or_2::<P, KIND, V>(pairs, &taps, round, put);
            }
        }
    }
}

/// The block at whole pixels: the pixel times 1 << post, minus bias.
///
/// # Safety
/// `from` must hold `h` rows of `reads` pixels.
#[target_feature(enable = "avx2")]
unsafe fn whole<P: Pixel, const KIND: u8>(from: From, post: u32, bias: __m256i, put: &Put<P>) {
    let count = _mm_cvtsi32_si128(post as i32);
    let half = _mm256_castsi256_si128(bias);
    let w = put.w;
    for r in 0..put.h {
        // SAFETY: the reads stay within the row and the writes within the block.
        unsafe {
            if w >= 16 {
                for c in (0..w).step_by(16) {
                    let value = if P::BYTES == 1 {
                        _mm256_cvtepu8_epi16(_mm_loadu_si128(from.at(r, c, 16).cast()))
                    } else {
                        _mm256_loadu_si256(from.at(r, 2 * c, 32).cast())
                    };
                    put.put16::<KIND>(r, c, _mm256_sub_epi16(_mm256_sll_epi16(value, count), bias));
                }
                continue;
            }
            let value = match (P::BYTES, w) {
                (1, 8) => _mm_cvtepu8_epi16(_mm_loadl_epi64(from.at(r, 0, 8).cast())),
                (1, _) => _mm_cvtepu8_epi16(_mm_cvtsi32_si128(from.at(r, 0, 4).cast::<i32>().read_unaligned())),
                (_, 8) => _mm_loadu_si128(from.at(r, 0, 16).cast()),
                _ => _mm_loadl_epi64(from.at(r, 0, 8).cast()),
            };
            let value = _mm_sub_epi16(_mm_sll_epi16(value, count), half);
            if w == 8 { put.put::<KIND, 8>(r, 0, value) } else { put_4_or_2::<P, KIND>(put, r, value) }
        }
    }
}

/// The intermediate buffer `pairs` in 16-bit numbers: two registers for each pair of
/// rows in a strip.
pub(super) const PAIRS: usize = 32 * (MAX_SIZE + 8);

/// The block with the corner (x, y) in `src`, `out.w` by `out.h` pixels, where
/// the dimensions are powers of two from 2 to 128. `filters` are the taps horizontally
/// and vertically and `pairs` how many pairs of them are not zero in that
/// direction: 2, 3 or 4, or 0 when the position is a whole pixel. A block that is
/// at most four wide always has 2 horizontally.
///
/// What is read is rows y + 1 - pairs.1 to y + h + pairs.1 - 1 and
/// `reads` pixels from x + 1 - pairs.0; it must lie in the plane. The pixels
/// must be within the bit depth.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn block<P: Pixel, const KIND: u8>(
    src: &PlaneRef<'_, P>,
    x: usize,
    y: usize,
    filters: (&[i16; 8], &[i16; 8]),
    pairs: (usize, usize),
    rnd: Rounding,
    work: &mut [i16],
    out: Out<'_, P, KIND>,
) {
    let (w, h) = (out.w, out.h);
    let (nx, ny) = pairs;
    assert!(w.is_power_of_two() && h.is_power_of_two() && (2..=MAX_SIZE).contains(&w) && (2..=MAX_SIZE).contains(&h));
    assert!(matches!(nx, 0 | 2..=4) && matches!(ny, 0 | 2..=4) && (w > 4 || nx <= 2) && work.len() >= PAIRS);
    assert!(P::BYTES == 2 || rnd.round0 == 3);
    let before = |at: usize, n: usize| (at + usize::from(n > 0)).checked_sub(n);
    let (Some(left), Some(top)) = (before(x, nx), before(y, ny)) else { panic!("the tile starts outside the plane") };
    let cols = reads(P::BYTES, w, nx);
    let rows = if ny == 0 { h } else { h + 2 * ny - 1 };
    assert!(left + cols <= src.width() && top + rows <= src.height());
    let from = From { at: src.ptr(left, top).cast(), stride: src.stride() * P::BYTES, row: cols * P::BYTES, rows };
    let bias = out.bias;
    let put = Put::new(&out, rnd.post);
    let pairs = work.as_mut_ptr().cast::<__m256i>();
    // Bytes are computed with halved taps, and the shift is then one less.
    let one = |add: i32, shift: u32| {
        if P::BYTES == 1 { Round::new::<16>(add / 2, shift - 1) } else { Round::new::<32>(add - (bias << shift), shift) }
    };
    let bias16 = _mm256_set1_epi16(bias as i16);
    // The second step multiplies by 128 when the position is a whole pixel in that direction.
    let left_over = rnd.round1 - 7;
    // SAFETY (all calls): the block that is read is checked above, the one written when
    // `out` was created, and `pairs` holds two registers for each pair of rows.
    unsafe {
        macro_rules! by_pairs {
            ($n:expr, $m:ident => $body:expr) => {
                match $n {
                    2 => { const $m: usize = 2; $body }
                    3 => { const $m: usize = 3; $body }
                    _ => { const $m: usize = 4; $body }
                }
            };
        }
        match (nx, ny) {
            (0, 0) => whole::<P, KIND>(from, rnd.post, bias16, &put),
            (_, 0) => {
                // Round2( Round2( s, round0 ), the rest ) in a single shift.
                let add = ((1 << rnd.round0) >> 1) + (((1 << left_over) >> 1) << rnd.round0);
                let round = one(add, rnd.round0 + left_over);
                by_pairs!(nx, H => only_across::<P, KIND, H>(from, filters.0, round, bias16, &put))
            }
            (0, _) => {
                let shift = rnd.round0 + left_over;
                let round = one((1 << shift) >> 1, shift);
                by_pairs!(ny, V => only_down::<P, KIND, V>(from, filters.1, round, bias16, pairs, &put))
            }
            _ => {
                let half = (1 << rnd.round0) >> 1;
                let across = if P::BYTES == 1 { Round::new::<16>(half / 2, rnd.round0 - 1) } else { Round::new::<32>(half, rnd.round0) };
                let down = Round::new::<32>(((1 << rnd.round1) >> 1) - (bias << rnd.round1), rnd.round1);
                by_pairs!(nx, H => by_pairs!(ny, V => both_ways::<P, KIND, H, V>(from, filters, across, down, pairs, &put)))
            }
        }
    }
}
